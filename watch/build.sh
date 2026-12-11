#!/bin/sh
# Build Agora Watch with hold-to-talk. The voice URL, certificate pin and key
# come from voice.cjs, so the app matches the endpoint the Mac serves.
#
#   AGORA_VOICE_BIND=192.168.1.20 agora/watch/build.sh FEED_URL --device-project DIR
#   AGORA_VOICE_BIND=127.0.0.1 agora/watch/build.sh http://localhost:18767/graph --output /tmp/Agora.app
#
# Other arguments go to `soma watch`. Use the AGORA_VOICE_* settings the
# endpoint runs with (its port especially). SOMA overrides the soma binary.
set -eu
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
feed=${1:?usage: AGORA_VOICE_BIND=IP build.sh FEED_URL (--output APP | --device-project DIR) [soma watch options]}
shift
soma=${SOMA:-$here/../../soma/_build/install/default/bin/soma}
if [ -n "${AGORA_VOICE_KEY:-}" ]; then
    echo "build.sh: unset AGORA_VOICE_KEY; the build reads the endpoint's key file" >&2
    exit 2
fi
info=$(node "$here/voice.cjs" --info)
field() { printf '%s' "$info" | node -e 'process.stdout.write(JSON.parse(require("fs").readFileSync(0, "utf8"))[process.argv[1]])' "$1"; }
exec "$soma" watch "$here/Agora.soma" --bundle-id org.soma.agora-watch --feed-url "$feed" \
    --voice-url "$(field url)" --voice-pin "$(field pin)" --voice-key-file "$(field keyFile)" "$@"
