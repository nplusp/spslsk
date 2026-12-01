#!/bin/bash
set -euo pipefail

echo "=== Spotify -> Soulseek Downloader (local slskd mode) ==="
echo ""

if docker compose version > /dev/null 2>&1; then
  COMPOSE="docker compose"
elif docker-compose version > /dev/null 2>&1; then
  COMPOSE="docker-compose"
else
  echo "ERROR: Neither 'docker compose' nor 'docker-compose' found."
  exit 1
fi

if ! docker info > /dev/null 2>&1; then
  echo "ERROR: Docker/OrbStack is not running."
  exit 1
fi

if [ ! -f .env ]; then
  echo "No .env found. Creating from template..."
  cp .env.example .env
  echo "Edit .env and re-run this script."
  exit 1
fi

set -a
source .env
set +a

if [ -z "${SLSKD_SLSK_USERNAME:-}" ] || [ "${SLSKD_SLSK_USERNAME}" = "your_soulseek_username" ]; then
  echo "ERROR: Set SLSKD_SLSK_USERNAME in .env"
  exit 1
fi

if [ -z "${SLSKD_SLSK_PASSWORD:-}" ] || [ "${SLSKD_SLSK_PASSWORD}" = "your_soulseek_password" ]; then
  echo "ERROR: Set SLSKD_SLSK_PASSWORD in .env"
  exit 1
fi

if [ -z "${SPOTIFY_CLIENT_ID:-}" ] || [ "${SPOTIFY_CLIENT_ID}" = "your_spotify_client_id" ]; then
  echo "ERROR: Set SPOTIFY_CLIENT_ID in .env"
  exit 1
fi

if [ -z "${SPOTIFY_CLIENT_SECRET:-}" ] || [ "${SPOTIFY_CLIENT_SECRET}" = "your_spotify_client_secret" ]; then
  echo "ERROR: Set SPOTIFY_CLIENT_SECRET in .env"
  exit 1
fi

if [ -z "${MUSIC_DIR:-}" ]; then
  echo "ERROR: Set MUSIC_DIR in .env (example: /Volumes/Elements)"
  exit 1
fi

# MUSIC_DIR may list several folders separated by ';' — all are shared.
IFS=';' read -r -a MUSIC_DIRS <<< "${MUSIC_DIR}"
for dir in "${MUSIC_DIRS[@]}"; do
  if [ ! -d "${dir}" ]; then
    echo "ERROR: MUSIC_DIR entry does not exist: ${dir}"
    exit 1
  fi
done

if [ "${SLSKD_API_KEY:-supersecretapikey123change_me}" = "supersecretapikey123change_me" ]; then
  RANDOM_KEY=$(openssl rand -hex 16 2>/dev/null || head -c 32 /dev/urandom | base64 | tr -d '/+=')
  if [ "$(uname)" = "Darwin" ]; then
    sed -i '' "s/supersecretapikey123change_me/${RANDOM_KEY}/" .env
  else
    sed -i "s/supersecretapikey123change_me/${RANDOM_KEY}/" .env
  fi
  SLSKD_API_KEY="${RANDOM_KEY}"
  echo "Generated random SLSKD_API_KEY and wrote it to .env"
fi

if [ "$(uname -s)" != "Darwin" ]; then
  echo "ERROR: This script is intended for macOS (Darwin)."
  exit 1
fi

ARCH="$(uname -m)"
case "${ARCH}" in
  arm64) ASSET_SUFFIX="osx-arm64" ;;
  x86_64) ASSET_SUFFIX="osx-x64" ;;
  *)
    echo "ERROR: Unsupported CPU architecture: ${ARCH}"
    exit 1
    ;;
esac

PROJECT_ROOT="$(pwd)"
LOCAL_ROOT="${PROJECT_ROOT}/slskd-local"
BIN_DIR="${LOCAL_ROOT}/bin"
APP_DIR="${LOCAL_ROOT}/app"
LOG_FILE="${LOCAL_ROOT}/slskd.log"
PID_FILE="${PROJECT_ROOT}/local-slskd.pid"
DOWNLOADS_DIR="${PROJECT_ROOT}/downloads"
INCOMPLETE_DIR="${DOWNLOADS_DIR}/.incomplete"

mkdir -p "${BIN_DIR}" "${APP_DIR}" "${DOWNLOADS_DIR}" "${INCOMPLETE_DIR}"

SLSKD_BIN="${BIN_DIR}/slskd"

if [ ! -x "${SLSKD_BIN}" ]; then
  echo "Downloading slskd binary for ${ASSET_SUFFIX}..."
  RELEASE_JSON="${LOCAL_ROOT}/release.json"
  ARCHIVE_FILE="${LOCAL_ROOT}/slskd.zip"
  curl -fsSL "https://api.github.com/repos/slskd/slskd/releases/latest" -o "${RELEASE_JSON}"

  DOWNLOAD_URL=$(python3 - "${RELEASE_JSON}" "${ASSET_SUFFIX}" <<'PY'
import json
import sys

release_file, suffix = sys.argv[1], sys.argv[2]
with open(release_file, "r", encoding="utf-8") as f:
    data = json.load(f)

needle = f"-{suffix}.zip"
for asset in data.get("assets", []):
    name = asset.get("name", "")
    if name.endswith(needle):
        print(asset["browser_download_url"])
        sys.exit(0)

raise SystemExit(f"Asset ending with {needle} not found")
PY
)

  curl -fL "${DOWNLOAD_URL}" -o "${ARCHIVE_FILE}"
  unzip -oq "${ARCHIVE_FILE}" -d "${BIN_DIR}"
  chmod +x "${SLSKD_BIN}"
fi

escape_yaml_double() {
  local value="$1"
  value="${value//\\/\\\\}"
  value="${value//\"/\\\"}"
  printf '"%s"' "${value}"
}

SHARES_YAML=""
for dir in "${MUSIC_DIRS[@]}"; do
  SHARES_YAML+="    - $(escape_yaml_double "${dir}")"$'\n'
done
DOWNLOADS_DIR_YAML=$(escape_yaml_double "${DOWNLOADS_DIR}")
INCOMPLETE_DIR_YAML=$(escape_yaml_double "${INCOMPLETE_DIR}")
API_KEY_YAML=$(escape_yaml_double "${SLSKD_API_KEY}")

cat > "${APP_DIR}/slskd.yml" <<EOF
web:
  authentication:
    api_keys:
      spotasoul:
        key: ${API_KEY_YAML}
        role: readwrite
        cidr: 0.0.0.0/0,::/0

shares:
  directories:
${SHARES_YAML}
directories:
  downloads: ${DOWNLOADS_DIR_YAML}
  incomplete: ${INCOMPLETE_DIR_YAML}
EOF

if [ -f "${PID_FILE}" ]; then
  OLD_PID="$(cat "${PID_FILE}" || true)"
  if [ -n "${OLD_PID}" ] && kill -0 "${OLD_PID}" 2>/dev/null; then
    echo "Stopping existing local slskd process (${OLD_PID})..."
    kill "${OLD_PID}" || true
    sleep 1
  fi
fi

if lsof -i ":5030" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "ERROR: Port 5030 is already in use."
  echo "Stop the conflicting service and retry."
  exit 1
fi

echo "Starting local slskd..."
SLSKD_APP_DIR="${APP_DIR}" \
SLSKD_SLSK_USERNAME="${SLSKD_SLSK_USERNAME}" \
SLSKD_SLSK_PASSWORD="${SLSKD_SLSK_PASSWORD}" \
SLSKD_REMOTE_CONFIGURATION=true \
"${SLSKD_BIN}" > "${LOG_FILE}" 2>&1 &

LOCAL_SLSKD_PID=$!
echo "${LOCAL_SLSKD_PID}" > "${PID_FILE}"

echo "Waiting for local slskd on http://localhost:5030 ..."
is_slskd_http_ready() {
  local code
  code="$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:5030" || true)"
  # slskd can legitimately answer 401/302 before UI auth;
  # anything except connection failure (000) is "ready enough".
  [ "${code}" != "000" ]
}

for _ in $(seq 1 30); do
  if is_slskd_http_ready; then
    break
  fi
  sleep 1
done

if ! is_slskd_http_ready; then
  echo "ERROR: local slskd did not start in time."
  echo "Check log: ${LOG_FILE}"
  exit 1
fi

echo "Starting backend container (without docker slskd dependency)..."
export HOST_DOWNLOADS_DIR="${DOWNLOADS_DIR}"
HOST_LIBRARY_DIR="${HOST_LIBRARY_DIR-$HOME}"
export HOST_LIBRARY_DIR
SLSKD_URL="http://host.docker.internal:5030" ${COMPOSE} up -d --build --no-deps backend

# Host helper: "Open folder" and the Finder folder picker. Restarted every
# run so an old helper without the picker does not linger on :8001.
HELPER_PID_FILE="${PROJECT_ROOT}/host-helper.pid"
if [ -f "${HELPER_PID_FILE}" ]; then
  kill "$(cat "${HELPER_PID_FILE}")" 2>/dev/null || true
  sleep 0.5
fi
nohup python3 "${PROJECT_ROOT}/host_helper.py" --downloads "${DOWNLOADS_DIR}" \
  --library "${HOST_LIBRARY_DIR}" --port 8001 > "${LOCAL_ROOT}/host-helper.log" 2>&1 &
echo $! > "${HELPER_PID_FILE}"

echo ""
echo "=== Ready (local slskd mode) ==="
echo "  App:         http://localhost:8000"
echo "  slskd:       http://localhost:5030"
echo "  slskd log:   ${LOG_FILE}"
echo "  slskd pid:   ${LOCAL_SLSKD_PID}"
echo ""
echo "Useful commands:"
echo "  tail -f ${LOG_FILE}"
echo "  docker logs -f spotify-slsk-backend"
echo "  kill \$(cat ${PID_FILE})"
