#!/usr/bin/env bash
# Build the browser runtime: CPython, Pillow, FreeType and libwebp in one small
# WebAssembly file, with everything the renderer does not use left out.
#
# Usage: web/runtime/build.sh <work-dir> <output-dir>
# With AUDIT=1, it keeps what audit.mjs needs to examine the Python code.
# The work directory keeps downloads and object files, so later runs are quick.
# It is never cleaned: use a new one after changing versions or flags.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p "${1:?work directory}" "${2:?output directory}"
WORK=$(cd "$1" && pwd)
OUT=$(cd "$2" && pwd)
JOBS=${JOBS:-$(nproc)}

# These versions decide the exact output: Pillow, FreeType and libwebp match the
# ones inside the Pillow wheel that the command line tool uses.
EMSDK=5.0.3
PYTHON=3.14.2
PILLOW=12.2.0
FREETYPE=2-14-3
WEBP=1.6.0

EMSDK_SHA=9a44a58bca0a3ea594ea7340d9a726cb58c772144dd37406d1c4e921823a75eb
PYTHON_SHA=452d758a660bf1faa31b0b5e39999721b6034421b1cb0a3a26223a344c4fa949
PILLOW_SHA=a830b1a40919539d07806aa58e1b114df53ddd43213d9c8b75847eee6c0182b5
FREETYPE_SHA=dc49de6b01a266eef4876a4dd34d9842c475d3e28ff2eff63bd2fb760ab56261
WEBP_SHA=e4ab7009bf0629fd11982d4c2aa83964cf244cffba7347ecd39019a9e38c4564

fetch() { # <name> <sha256> <url>
  local dir=$WORK/$1
  [ -f "$dir/.unpacked" ] && return
  echo "Fetching $1"
  curl -fsSL --retry 3 -o "$dir.tar.gz" "$3"
  echo "$2  $dir.tar.gz" | sha256sum --check --quiet
  mkdir -p "$dir"
  tar xzf "$dir.tar.gz" -C "$dir" --strip-components=1
  touch "$dir/.unpacked"
}

GITHUB=https://github.com
fetch "emsdk-$EMSDK" "$EMSDK_SHA" "$GITHUB/emscripten-core/emsdk/archive/refs/tags/$EMSDK.tar.gz"
fetch "cpython-$PYTHON" "$PYTHON_SHA" "$GITHUB/python/cpython/archive/refs/tags/v$PYTHON.tar.gz"
fetch "freetype-$FREETYPE" "$FREETYPE_SHA" "$GITHUB/freetype/freetype/archive/refs/tags/VER-$FREETYPE.tar.gz"
fetch "libwebp-$WEBP" "$WEBP_SHA" "https://storage.googleapis.com/downloads.webmproject.org/releases/webp/libwebp-$WEBP.tar.gz"
fetch "pillow-$PILLOW" "$PILLOW_SHA" "https://files.pythonhosted.org/packages/8c/21/c2bcdd5906101a30244eaffc1b6e6ce71a31bd0742a01eb89e660ebfac2d/pillow-$PILLOW.tar.gz"

logged() { # <log name> <command...>: show the log only when the command fails
  local log=$WORK/$1.log
  shift
  "$@" >"$log" 2>&1 || { tail -40 "$log"; exit 1; }
}

CPYTHON=$WORK/cpython-$PYTHON
HOST_PYTHON=$WORK/host/python
build_host_python() {
  mkdir -p "$WORK/host"
  cd "$WORK/host"
  "$CPYTHON/configure" --disable-test-modules --with-ensurepip=no
  make -j"$JOBS"
}
if [ ! -x "$HOST_PYTHON" ]; then
  echo "Building Python for this machine, which the cross build needs"
  (logged host build_host_python)
fi

EMSDK_DIR=$WORK/emsdk-$EMSDK
if [ ! -x "$EMSDK_DIR/upstream/emscripten/emcc" ]; then
  echo "Installing Emscripten"
  logged emsdk "$EMSDK_DIR/emsdk" install "$EMSDK"
  logged emsdk "$EMSDK_DIR/emsdk" activate "$EMSDK"
fi
export EMSDK_QUIET=1
# shellcheck disable=SC1091
source "$EMSDK_DIR/emsdk_env.sh"

echo "Packing the Python code"
export PYTHONDONTWRITEBYTECODE=1
"$HOST_PYTHON" "$HERE/bundle.py" "$WORK" "$OUT"

# Copies of the C sources without what this Python code cannot reach.
BUILD=$WORK/${AUDIT:+audit-}build
"$HOST_PYTHON" "$HERE/prepare.py" "$WORK" "$BUILD" "$OUT" ${AUDIT:+--audit}
CPYTHON=$BUILD/python
PIL=$BUILD/pillow

# Link-time optimisation lets the linker drop unused code across all libraries.
SIZE="-Os -flto -sSUPPORT_LONGJMP=wasm"  # Set-up code, which runs once.
SPEED="-O3 -flto -sSUPPORT_LONGJMP=wasm" # The interpreter, drawing and encoding.

TARGET=$BUILD/target
configure_python() {
  mkdir -p "$TARGET"
  cd "$TARGET"
  cp "$CPYTHON/Tools/wasm/emscripten/config.site-wasm32-emscripten" config.site
  # Leave out every optional C module that the renderer does not import.
  sed 's/.*/py_cv_module_&=n\/a/' "$HERE/disabled-modules.txt" >>config.site
  # Naming these libraries keeps configure from downloading ports of them.
  CONFIG_SITE=$TARGET/config.site \
    LIBSQLITE3_LIBS=-lsqlite3 ZLIB_LIBS=-lz BZIP2_LIBS=-lbz2 \
    emconfigure "$CPYTHON/configure" -C \
    --host=wasm32-unknown-emscripten --build="$("$CPYTHON/config.guess")" \
    --with-build-python="$HOST_PYTHON" --without-pymalloc --without-mimalloc --without-doc-strings \
    --disable-test-modules --disable-ipv6 --with-ensurepip=no
  cp Modules/config.c all-modules.c
}
build_python() {
  cd "$TARGET"
  # List only the modules that the Python code imports.
  awk -F'"' 'NR == FNR { if (/^@/) keep[substr($0, 2)]; next }
    /^ *[{]"[a-z_]+", / && !($2 in keep) { next } 1' "$OUT/names.txt" all-modules.c >config.new
  cmp -s config.new Modules/config.c || cp config.new Modules/config.c
  # Set the flags only now: optimising each of configure's probes is slow.
  # binascii has its own checksum code, so it does not need zlib.
  emmake make -j"$JOBS" OPT="-DNDEBUG $SPEED" MODULE_BINASCII_CFLAGS= libpython3.14.a
}
if [ ! -f "$TARGET/all-modules.c" ]; then
  echo "Configuring Python for WebAssembly"
  (logged configure configure_python)
fi
echo "Building Python for WebAssembly"
(logged target build_python)

compile() { # <name> <flags> <source...>: one archive per library
  local name=$1 flags=$2 key dir
  shift 2
  # The same flags and sources give the same objects.
  key=$({ echo "$flags"; cat "$@" "$HERE"/freetype/*.h "$HERE"/freetype/*/*/*.h; } | sha256sum | cut -c1-12)
  dir=$WORK/obj/$name-$key
  ARCHIVES+=("$dir/lib.a")
  [ -f "$dir/lib.a" ] && return
  echo "Building $name"
  mkdir -p "$dir"
  # Sources in different folders share names, so number the object files.
  printf '%s\n' "$@" | nl -ba -w1 -s' ' | xargs -P "$JOBS" -L1 sh -c \
    "emcc $flags -c \"\$2\" -o \"\$0/\$1.o\"" "$dir"
  emar rcs "$dir/lib.a" "$dir"/*.o
}
ARCHIVES=()

FT=$BUILD/freetype
FT_INCLUDES="-I$HERE/freetype -I$FT/include -DFT_CONFIG_OPTIONS_H='<ftoption-small.h>'"
compile freetype "$SIZE $FT_INCLUDES -DFT2_BUILD_LIBRARY" \
  "$FT"/src/{autofit/autofit,base/ftbase,base/ftbitmap,base/ftdebug,base/ftglyph,base/ftinit,base/ftmm,base/ftstroke,base/ftsystem,sfnt/sfnt,smooth/smooth,truetype/truetype}.c

WP=$BUILD/webp
compile webp "$SPEED -I$WP" \
  "$WP"/src/{dec,demux,dsp,enc,mux,utils}/*.c "$WP"/sharpyuv/*.c

PY_INCLUDES="-I$CPYTHON/Include -I$TARGET"
PIL_FLAGS="$SPEED $PY_INCLUDES $FT_INCLUDES -I$WP/src -I$PIL/libImaging -DPILLOW_VERSION='\"$PILLOW\"'"
compile pillow "$PIL_FLAGS" \
  "$PIL"/{_imaging,_imagingft,_imagingmath,decode,encode,map,display,outline,path}.c "$PIL"/libImaging/*.c
# Pillow's modules are normally separate files, and this one repeats two helpers.
compile pillow-webp "$PIL_FLAGS -DImagingSectionEnter=WebPSectionEnter -DImagingSectionLeave=WebPSectionLeave" \
  "$PIL/_webp.c"

echo "Linking"
# shellcheck disable=SC2046,SC2086
emcc $SPEED $PY_INCLUDES ${AUDIT:+-DAUDIT} "$HERE/main.c" \
  "${ARCHIVES[@]}" "$TARGET/libpython3.14.a" $(find "$TARGET/Modules" -name '*.a') \
  -o "$OUT/runtime.mjs" \
  -sMODULARIZE -sEXPORT_ES6 -sENVIRONMENT=worker,node -sFILESYSTEM=0 \
  -sALLOW_MEMORY_GROWTH -sMAXIMUM_MEMORY=2GB -sSTACK_SIZE=5MB \
  -sALLOW_TABLE_GROWTH \
  -sEXPORTED_FUNCTIONS=_malloc -sEXPORTED_RUNTIME_METHODS=ccall,HEAPU8 \
  ${LINK_FLAGS:-}

if [ -z "${AUDIT:-}" ]; then
  echo "Moving out functions that normal use never runs"
  # Custom descriptors are too new for browsers.
  SPLIT="$EMSDK_DIR/upstream/bin/wasm-split --all-features --disable-custom-descriptors"
  mv "$OUT/runtime.wasm" "$BUILD/whole.wasm"
  $SPLIT --instrument "$BUILD/whole.wasm" -o "$OUT/instrumented.wasm"
  for run in svg:60 gif:6 webp:6; do
    echo "${run%:*} ${run#*:}"
  done | xargs -P "$JOBS" -L1 sh -c \
    "node '$HERE/profile.mjs' '$OUT' instrumented.wasm \"$BUILD/\$0.profile\" \$0 \$1"
  $SPLIT --merge-profiles "$BUILD"/{svg,gif,webp}.profile -o "$BUILD/profile"
  mv "$OUT/instrumented.wasm" "$BUILD/"
  $SPLIT "$BUILD/whole.wasm" --profile="$BUILD/profile" \
    -o1 "$OUT/runtime.wasm" -o2 "$OUT/rare.wasm" ${LINK_FLAGS:+-g}
fi
ls -l "$OUT"
