#!/bin/sh
# User-local Tesseract 5.3.4 (extracted .debs, no sudo). Sets its libs and language data.
P="$HOME/opt/tesseract/root/usr"
export LD_LIBRARY_PATH="$P/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export TESSDATA_PREFIX="$P/share/tesseract-ocr/5/tessdata"
exec "$P/bin/tesseract" "$@"
