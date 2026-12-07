#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

ROOT="$HOME/hamrah-mobile-ai"
MODEL_DIR="$ROOT/models"
REPO="$ROOT/llama.cpp"
MODEL="$MODEL_DIR/qwen2.5-0.5b-instruct-q4_k_m.gguf"

echo "HAMRAH Android local AI setup"
echo "This downloads/builds llama.cpp and downloads a ~491 MB GGUF model."
echo "Keep at least 2 GB free and connect to Wi-Fi."
pkg update -y
pkg upgrade -y
pkg install -y git cmake clang make pkg-config wget curl

mkdir -p "$MODEL_DIR"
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
if [ ! -x "$SERVER" ] || [ ! -s "$MODEL" ]; then
  echo "Run the setup script first."
  exit 1
fi
echo "HAMRAH local model: http://127.0.0.1:8080"
echo "Keep Termux open while using local AI."
exec "$SERVER" -m "$MODEL" --host 127.0.0.1 --port 8080 \
  --ctx-size 1024 --threads 2 --n-gpu-layers 0 \
  --cors-allow-origin "*"
EOF
chmod +x "$ROOT/start-hamrah-ai.sh"

echo
echo "Setup completed. Start the model with:"
echo "bash ~/hamrah-mobile-ai/start-hamrah-ai.sh"
