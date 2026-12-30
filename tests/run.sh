#!/bin/sh
# Everything on this computer: a real LiveKit server, the six endpoints, and both libraries against them.
# LIVEKIT=path/to/livekit-server PYTHON=python3 sh tests/run.sh
cd "$(dirname "$0")/.." || exit 1
D=$(mktemp -d); PYTHON=${PYTHON:-python3}
export LIVEKIT_URL=ws://127.0.0.1:17890 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=only-for-this-computer-0123456789abcdef
export BOTS='{"token-ana":"ana","token-ben":"ben"}' CHATS='{"python":["ana"],"rust":["ana"]}' PORT=17895
export KARBO_URL=http://127.0.0.1:$PORT SOUNDS=$D
cat > "$D/lk.yaml" <<Y
port: 17890
bind_addresses: [127.0.0.1]
rtc: {tcp_port: 17891, port_range_start: 57100, port_range_end: 57150, use_external_ip: false, enable_loopback_candidate: true}
keys: {$LIVEKIT_API_KEY: $LIVEKIT_API_SECRET}
webhook: {api_key: $LIVEKIT_API_KEY, urls: ["http://127.0.0.1:17896/livekit/webhook"]}
logging: {level: error}
Y
ffmpeg -v error -f lavfi -i sine=440:d=60 -af volume=2 "$D/long.mp3" -f lavfi -i sine=660:d=0.6 -map 1 "$D/short.wav"
echo "not a song" > "$D/broken.mp3"
"${LIVEKIT:-livekit-server}" --config "$D/lk.yaml" > "$D/lk.log" 2>&1 & A=$!
"$PYTHON" server/app.py > "$D/ref.log" 2>&1 & B=$!
trap 'kill $A $B 2>/dev/null; rm -r "$D"' EXIT
sleep 2; bad=0
case $1 in ""|server) timeout 50 "$PYTHON" tests/test_server.py || bad=1;; esac
case $1 in ""|python) timeout 50 "$PYTHON" tests/test_voice.py || bad=1
    KARBO_TOKEN=token-ana CHAT=python SOUND=$D/short.wav timeout 40 "$PYTHON" python/all_commands.py | tee "$D/py.txt"
    grep -q "to the end: True" "$D/py.txt" || bad=1;; esac
case $1 in ""|rust) (cd rust && timeout "${T:-600}" cargo test --test voice -- --nocapture) || bad=1
    (cd rust && KARBO_TOKEN=token-ana CHAT=rust SOUND=$D/short.wav timeout "${T:-600}" cargo run -q --example all_commands) | tee "$D/rs.txt"
    grep -q "to the end: true" "$D/rs.txt" || bad=1;; esac
[ $bad = 0 ] || tail -n 5 "$D/lk.log" "$D/ref.log"
exit $bad
