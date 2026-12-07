#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

ROOT="$HOME/hamrah-mobile-ai"
MODEL_DIR="$ROOT/models"
REPO="$ROOT/llama.cpp"
MODEL="$MODEL_DIR/qwen2.5-0.5b-instruct-q4_k_m.gguf"
DASHBOARD="$HOME/hamrah-ai-trader-"

echo "HAMRAH Android local AI setup"
echo "This downloads/builds llama.cpp and downloads a ~491 MB GGUF model."
echo "Keep at least 2 GB free and connect to Wi-Fi."
pkg update -y
pkg upgrade -y
pkg install -y git cmake clang make pkg-config wget curl python libandroid-spawn

mkdir -p "$MODEL_DIR"
if [ ! -d "$DASHBOARD/.git" ]; then
  git clone --depth 1 https://github.com/jakshilton-ai/hamrah-ai-trader-.git "$DASHBOARD"
else
  git -C "$DASHBOARD" pull --ff-only
fi
if [ ! -d "$REPO/.git" ]; then
  git clone --depth 1 https://github.com/ggml-org/llama.cpp.git "$REPO"
fi

if [ ! -x "$REPO/build/bin/llama-server" ]; then
  cmake -S "$REPO" -B "$REPO/build" \
    -DCMAKE_BUILD_TYPE=Release \
    -DGGML_NATIVE=ON \
    -DGGML_OPENMP=OFF \
    -DLLAMA_BUILD_SERVER=ON
  cmake --build "$REPO/build" --target llama-server -j 2
fi

if [ ! -s "$MODEL" ]; then
  curl -L --fail --retry 3 \
    "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf" \
    -o "$MODEL"
fi

cat > "$ROOT/start-hamrah-ai.sh" <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
ROOT="$HOME/hamrah-mobile-ai"
MODEL="$ROOT/models/qwen2.5-0.5b-instruct-q4_k_m.gguf"
SERVER="$ROOT/llama.cpp/build/bin/llama-server"
DASHBOARD="$HOME/hamrah-ai-trader-"
if [ ! -x "$SERVER" ] || [ ! -s "$MODEL" ] || [ ! -f "$DASHBOARD/index.html" ]; then
  echo "Run the setup script first."
  exit 1
fi
echo "Starting local model and local HAMRAH dashboard..."
"$SERVER" -m "$MODEL" --host 127.0.0.1 --port 8080 \
  --ctx-size 1024 --threads 2 --n-gpu-layers 0 \
  --cors-allow-origin "*" > "$ROOT/llama-server.log" 2>&1 &
MODEL_PID=$!
cleanup(){ kill "$MODEL_PID" 2>/dev/null || true; }
trap cleanup EXIT INT TERM
sleep 3
echo "Open http://127.0.0.1:8081 in Chrome."
echo "Keep this Termux session running while using local AI."
python -m http.server 8081 --bind 127.0.0.1 --directory "$DASHBOARD"
EOF
chmod +x "$ROOT/start-hamrah-ai.sh"

echo
echo "Setup completed. Start the model with:"
echo "bash ~/hamrah-mobile-ai/start-hamrah-ai.sh"
echo "Then open http://127.0.0.1:8081 in Chrome."
